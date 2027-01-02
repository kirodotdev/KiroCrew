import { isValidElement, memo, useContext, type ComponentType, type ReactNode } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import type { Nodes, Parent } from 'mdast'
import type { PluggableList } from 'unified'
import { CodeBlock } from '../CodeBlock'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { isThisDashboardUrl } from '../../utils/internalNav'
import { capWhitespaceRuns } from '../../utils/markdownDepthBound'
import { PeerContentCtx } from './contexts'
import { ELEMENT_OVERRIDES } from './elements'
import { MarkdownTable } from './MarkdownTable'
import { REMARK_SOURCE_PLUGINS } from './remarkBase'
import { remarkSoftBreaks } from './treeTransforms'
import { MD_FLOW_ROOT_CLS, MD_PARAGRAPH_CLS } from './typography'

/**
 * The markdown another machine's text may draw (`PeerContentCtx`: a connected
 * crew's room message): text and its line breaks, paragraphs, headings,
 * emphasis and strikethrough, lists, tables, quotes, horizontal rules, code
 * (copy only, whatever its language), and web or mail links that do not name
 * this dashboard. Every other node, an image, raw HTML (a widget,
 * a picture, a recording), a footnote, a reference or any other link among
 * them, shows as the text it was written as, so nothing in the message reads
 * from or acts on this machine.
 */
const PEER_MDAST_TYPES: ReadonlySet<string> = new Set([
  'root', 'text', 'paragraph', 'heading', 'thematicBreak', 'break', 'blockquote', 'list', 'listItem',
  'table', 'tableRow', 'tableCell', 'emphasis', 'strong', 'delete', 'inlineCode', 'code', 'link',
])

/** Parents whose children are blocks, where source text needs a paragraph of its own. */
const FLOW_PARENTS: ReadonlySet<string> = new Set(['root', 'blockquote', 'listItem'])

function isPeerLink(url: string): boolean {
  return /^(https?|mailto):/i.test(url) && !isThisDashboardUrl(url)
}

const textOf = (node: Nodes): string => 'value' in node ? node.value : 'children' in node ? node.children.map(textOf).join('') : ''

/** Replaces each node PEER_MDAST_TYPES does not hold, and each link `isPeerLink` refuses, with its source text. */
function remarkPeerSourceText() {
  return (tree: Parent, file: { value: unknown }) => {
    const source = String(file.value)
    const walk = (parent: Parent) => {
      parent.children.forEach((node, i) => {
        if (PEER_MDAST_TYPES.has(node.type) && (node.type !== 'link' || isPeerLink(node.url))) {
          if ('children' in node) walk(node)
          return
        }
        const from = node.position?.start.offset
        const to = node.position?.end.offset
        // Raw HTML keeps its own value, which leaves out a surrounding quote's or list's markers.
        const text = { type: 'text' as const, value: node.type === 'html' ? node.value : from != null && to != null ? source.slice(from, to) : textOf(node) }
        // A block (an HTML block, a footnote) keeps a paragraph's spacing.
        parent.children[i] = FLOW_PARENTS.has(parent.type) ? { type: 'paragraph', children: [text] } : text
      })
    }
    walk(tree)
  }
}

// Before the soft-break pass, which drops a line break beside an image: here an image is already its text.
// No callout pass: this renderer has no callout title or icon, so a `> [!NOTE]` quote stays a quote.
const PEER_PLUGINS: PluggableList = [...REMARK_SOURCE_PLUGINS, remarkPeerSourceText]
const PEER_PLUGINS_WITH_BREAKS: PluggableList = [...PEER_PLUGINS, remarkSoftBreaks]

const PEER_COMPONENTS: Components = {
  ...ELEMENT_OVERRIDES,
  p({ children }) { return <p className={MD_PARAGRAPH_CLS}>{children}</p> },
  table({ node, children }) { return <MarkdownTable node={node}>{children}</MarkdownTable> },
  pre({ children }) {
    const code = isValidElement<{ className?: string; children?: ReactNode }>(children) ? children.props : undefined
    return <CodeBlock code={String(code?.children ?? '').replace(/\n$/, '')} lang={/language-(\S+)/.exec(code?.className ?? '')?.[1]} complete />
  },
  code({ children }) { return <code className="bg-bg-elevated px-1.5 py-0.5 rounded text-sm font-mono">{children}</code> },
  a({ href, children }) {
    return <a href={href} target="_blank" rel="noopener noreferrer" className="text-accent underline underline-offset-2 decoration-accent/40 hover:decoration-accent">{children}</a>
  },
}

/** Another machine's text, drawn with PEER_MDAST_TYPES only. Parsed again only when the text changes, not on each poll. */
const PeerMarkdown = memo(function PeerMarkdown({ content, softBreaks }: { content: string; softBreaks?: boolean }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  return (
    <div className={`${MD_FLOW_ROOT_CLS} [overflow-wrap:anywhere]`}>
      <ReactMarkdown remarkPlugins={softBreaks ? PEER_PLUGINS_WITH_BREAKS : PEER_PLUGINS} components={PEER_COMPONENTS}>{capWhitespaceRuns(content)}</ReactMarkdown>
    </div>
  )
})

/** This computer's markdown renderer, except that under `PeerContentCtx` (another machine's text) only PeerMarkdown draws. */
export function withPeerMarkdown<P extends { content: string; softBreaks?: boolean }>(Own: ComponentType<P>) {
  // Memoized like the renderer it wraps, so the module's default export stays a memo boundary.
  return memo(function MarkdownRenderer(props: P) {
    useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
    return useContext(PeerContentCtx) ? <PeerMarkdown content={props.content} softBreaks={props.softBreaks} /> : <Own {...props} />
  })
}
