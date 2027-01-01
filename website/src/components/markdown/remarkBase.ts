/**
 * The parse-side remark plugins every Markdown-to-HTML path in the chat shares:
 * the transcript renderer and the rich-text copy. One list, so the copy parses
 * a reply exactly the way the transcript does.
 *
 * ORDER IS LOAD-BEARING. `remarkBoundDepth` first, because it bounds the
 * parsed tree's depth ahead of remark-gfm's recursive post-parse transform.
 * `remark-cjk-friendly` before remark-gfm, because it changes how emphasis
 * delimiters are classified, and its strikethrough companion after, because
 * it extends gfm's own `~~` construct. `remarkGfmAlerts` after gfm, so a
 * `> [!NOTE]` quote is already a parsed blockquote when it becomes a callout.
 *
 * `REMARK_SOURCE_PLUGINS` is the same list without the callout pass, for the
 * processors that stringify a tree back to Markdown: a copied quote keeps its
 * `[!NOTE]` line as written.
 */
import remarkGfm from 'remark-gfm'
import remarkCjkFriendly from 'remark-cjk-friendly'
import remarkCjkFriendlyGfmStrikethrough from 'remark-cjk-friendly-gfm-strikethrough'
import type { PluggableList } from 'unified'
import { remarkBoundDepth } from '../../utils/markdownDepthBound'
import { remarkGfmAlerts } from './remarkGfmAlerts'

export const REMARK_SOURCE_PLUGINS: PluggableList = [
  remarkBoundDepth,
  remarkCjkFriendly,
  remarkGfm,
  remarkCjkFriendlyGfmStrikethrough,
]

export const REMARK_BASE_PLUGINS: PluggableList = [...REMARK_SOURCE_PLUGINS, remarkGfmAlerts]
