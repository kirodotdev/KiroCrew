/**
 * A GFM alert callout's title row and glyph (`remarkGfmAlerts`), drawn from the
 * custom tags `rehypeMarkdownHooks` gives them after the sanitizer. The markup
 * keeps the documented classes (website/docs/theming-contract.md, *Markdown
 * hooks*); the default look is in styles/markdown-hooks.css.
 */
import type { Element as HastElement } from 'hast'
import type React from 'react'
import { Info, Lightbulb, MessageSquareWarning, OctagonAlert, TriangleAlert, type LucideIcon } from 'lucide-react'
import { directionProps } from './contentDirection'

const CALLOUT_ICONS: ReadonlyMap<string, LucideIcon> = new Map([
  ['note', Info],
  ['tip', Lightbulb],
  ['important', MessageSquareWarning],
  ['warning', TriangleAlert],
  ['caution', OctagonAlert],
])

export function CalloutTitle({ node, children }: { node?: HastElement; children?: React.ReactNode }) {
  return <p className="mc-callout-title" {...directionProps(node)}>{children}</p>
}

export function CalloutIcon({ node }: { node?: HastElement }) {
  const Icon = CALLOUT_ICONS.get(String(node?.properties?.dataKind ?? '')) ?? Info
  return <span className="mc-callout-icon" aria-hidden="true"><Icon className="lucide-inline" /></span>
}
