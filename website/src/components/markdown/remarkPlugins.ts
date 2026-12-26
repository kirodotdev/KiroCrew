/**
 * The exact ordered remark pipeline used by MarkdownRenderer and source-side
 * consumers that must agree with Preview's Markdown grammar.
 *
 * ORDER IS LOAD-BEARING. The shared base applies the depth bound, CJK-friendly
 * emphasis, GFM, then CJK-friendly strikethrough. Math disables single-dollar
 * parsing so currency stays text. LaTeX delimiters run before autolink and the
 * verbatim pass, matching Preview's renderer composition.
 */
import type { PluggableList } from 'unified'
import remarkMath from 'remark-math'

import remarkAutolinkRules from '../../utils/remarkAutolinkRules'
import { remarkLatexDelimiters } from '../../utils/remarkLatexDelimiters'
import { REMARK_BASE_PLUGINS } from './remarkBase'
import { ALLOWED_TAGS, VERBATIM_CONTENT_TAGS, remarkVerbatimUnknownTags } from './sanitize'

export const REMARK_PLUGINS: PluggableList = [
  ...REMARK_BASE_PLUGINS,
  [remarkMath, { singleDollarTextMath: false }],
  [remarkLatexDelimiters, { verbatimTag: (tag: string) => VERBATIM_CONTENT_TAGS.has(tag) || !ALLOWED_TAGS.has(tag) }],
  remarkAutolinkRules,
  remarkVerbatimUnknownTags,
]
