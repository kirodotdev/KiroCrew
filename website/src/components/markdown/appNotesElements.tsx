/**
 * The element renderers of the `appNotes` profile (rfc-app-release-notes §4.3):
 * an app's release notes, which the app can rewrite at any time, drawn so that
 * nothing in them reads as a host object or a host action. `MarkdownRenderer.tsx`
 * composes them with the profile's plugin chain; nothing else may.
 *
 * - A link works only when it leaves the dashboard over `https:`, and it names
 *   the host it goes to. Anything else (relative, `/…`, `#…`, same-origin,
 *   another scheme) is its text.
 * - An image is its alt text. No media element is ever drawn, so opening the
 *   dialog fetches nothing.
 * - Inline code is plain code: no path, file or session chip. Fenced code,
 *   mermaid and math included, is the read-only block with a copy button.
 * - A heading is drawn one level below the section title it sits under, and
 *   carries no `id`, so an app cannot name an element of the page.
 */
import type React from 'react'
import type { Components, ExtraProps } from 'react-markdown'
import { CodeBlock } from '../CodeBlock'
import { ELEMENT_OVERRIDES, sp } from './elements'
import { CHIP_BASE } from './InlineCode'
import { MD_HEADING_CLS, MD_PARAGRAPH_CLS, MD_TABLE_CELL_CLS, MD_TABLE_HEAD_CELL_CLS } from './typography'

/** The elements the profile draws. Any other element is unwrapped to its children. */
export const APP_NOTES_ELEMENTS: readonly string[] = [
  'p', 'a', 'strong', 'em', 'del', 'code', 'pre', 'br', 'hr', 'blockquote',
  'ul', 'ol', 'li', 'input', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'table', 'thead', 'tbody', 'tr', 'th', 'td', 'img', 'sup',
]

/** `href` as a working link: an absolute `https:` URL off this dashboard's origin, with no credentials. */
export function appNotesLinkTarget(href: unknown, origin: string = window.location.origin): { href: string; host: string } | null {
  if (typeof href !== 'string' || !href) return null
  let url: URL
  try {
    url = new URL(href)
  } catch {
    return null
  }
  if (url.protocol !== 'https:' || url.username || url.password || !url.host) return null
  if (url.origin === origin) return null
  return { href: url.href, host: url.host }
}

function AppNotesLink({ href, children }: React.AnchorHTMLAttributes<HTMLAnchorElement> & ExtraProps) {
  const target = appNotesLinkTarget(href)
  if (!target) return <span data-app-notes-text-link="">{children}</span>
  return (
    <>
      <a href={target.href} target="_blank" rel="noopener noreferrer" className="text-accent underline underline-offset-2 break-words">{children}</a>
      {' '}
      <span className="text-muted text-[12px] break-all" translate="no" data-testid="app-notes-link-host">{target.host}</span>
    </>
  )
}

/** Body level `n` drawn one level below its usual size; `#` and `##` (`##` only through a
 *  setext underline) count as `###`, since a body sits under its section's own `##`. */
function shiftedHeading(level: number) {
  const n = Math.max(level, 3)
  const Tag = `h${Math.min(n + 2, 6)}` as 'h5' | 'h6'
  const cls = MD_HEADING_CLS[Math.min(n, 5)]
  return function AppNotesHeading({ node, children }: React.HTMLAttributes<HTMLHeadingElement> & ExtraProps) {
    return <Tag {...sp(node)} className={cls}>{children}</Tag>
  }
}

export const APP_NOTES_COMPONENTS = {
  ...ELEMENT_OVERRIDES,
  h1: shiftedHeading(1),
  h2: shiftedHeading(2),
  h3: shiftedHeading(3),
  h4: shiftedHeading(4),
  h5: shiftedHeading(5),
  h6: shiftedHeading(6),
  code({ className, children, ...props }) {
    const { 'data-fenced': fenced } = props as Record<string, unknown>
    if (fenced === undefined) return <code className={CHIP_BASE}>{children}</code>
    // remark-math marks `$$` math `language-math`, so math reaches here as code too.
    const lang = /language-(\S+)/.exec(className || '')?.[1]
    return <CodeBlock code={String(children ?? '').replace(/\n$/, '')} lang={lang} complete={true} />
  },
  pre({ children }) { return <>{children}</> },
  p({ node, children }) { return <p {...sp(node)} className={MD_PARAGRAPH_CLS}>{children}</p> },
  a: AppNotesLink,
  img({ alt }) { return alt ? <span>{alt}</span> : null },
  blockquote({ children }) { return <blockquote className="border-l-2 border-border pl-3 text-muted mt-[0.75em]">{children}</blockquote> },
  table({ children }) { return <div className="overflow-x-auto mt-[0.75em]"><table className="min-w-full border-collapse">{children}</table></div> },
  th({ children }) { return <th className={MD_TABLE_HEAD_CELL_CLS}>{children}</th> },
  td({ children }) { return <td className={MD_TABLE_CELL_CLS}>{children}</td> },
} as Components
