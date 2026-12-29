import { createContext, useContext, useState } from 'react'
import { setCodeWrap, useCodeWrap } from '../hooks/useCodeWrap'
import { APPROVAL_COMMAND_TAG } from '../lib/approvalNotificationBody'

/** Fence tags whose content is prose, not source code. A markdown paragraph is
 *  one long source line, so rendering it under `white-space: pre` turns every
 *  paragraph into a horizontal scrub — these tags soft-wrap instead. The set
 *  stays small and explicit: an unknown or missing tag is code and KEEPS the
 *  horizontal scroll (that is the reported requirement, not an oversight).
 *  `error-report` is the dashboard's own tag (utils/errorReport.prompt.ts):
 *  a `- Message: …` line is one long sentence, and clipping it at the bubble
 *  edge hid the very text the user asked the agent to diagnose. The approval
 *  command tag (lib/approvalNotificationBody.ts) is here for the same reason:
 *  the feed row that authorizes a command must show all of it, and a shell
 *  line wider than the feed column would otherwise scroll off the edge. */
const PROSE_LANGS = new Set(['markdown', 'md', 'text', 'txt', 'plaintext', 'plain', 'error-report', APPROVAL_COMMAND_TAG])
const isProseLang = (lang?: string) => !!lang && PROSE_LANGS.has(lang.toLowerCase())

/** Fence tags that the host of a transcript draws wrapped, as `CodeBlock`'s own
 *  prose tags are: the first word of the info string, in lower case.
 *  `ChatEmbed` fills it from its `proseFences` prop. Every other surface sees
 *  the empty default, so a tag an app defines changes only that app's chat. */
export const ProseFencesContext = createContext<ReadonlySet<string>>(new Set())

/** The context value for a host's list: trimmed, lower case, empty tags dropped. */
export function proseFenceSet(tags: readonly string[]): ReadonlySet<string> {
  return new Set(tags.map(t => t.trim().toLowerCase()).filter(Boolean))
}

/**
 * Whether a block tagged `lang` shows its long lines wrapped, and the press
 * that flips it. One chat setting every code block follows, read-only or being
 * edited: a press on any block sets it, and until the first press each block
 * keeps its own default (a prose tag wraps, code scrolls). A host can add its
 * own prose tags (`ChatEmbed`'s `proseFences`): an app that defines a fence
 * for a record or a reply, not for source code.
 *
 * A press the storage refused still applies for this page; `saveFailed` is
 * then true so the block can say the choice will not survive a reload.
 */
export function useCodeBlockWrap(lang?: string) {
  const hostProse = useContext(ProseFencesContext)
  const prose = isProseLang(lang) || (!!lang && hostProse.has(lang.toLowerCase()))
  const codeWrap = useCodeWrap()
  const isWrapped = codeWrap === 'auto' ? prose : codeWrap === 'wrap'
  const [saveFailed, setSaveFailed] = useState(false)
  const toggle = () => { setSaveFailed(!setCodeWrap(isWrapped ? 'nowrap' : 'wrap')) }
  const dismissSaveFailed = () => { setSaveFailed(false) }
  return { isWrapped, toggle, saveFailed, dismissSaveFailed }
}
