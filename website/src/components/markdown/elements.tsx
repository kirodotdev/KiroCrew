import React, { useContext } from 'react'
import type { Components } from 'react-markdown'
import type { Element as HastElement } from 'hast'
import { TAG_ATTRS } from './sanitize'
import { CopyableBlockquote } from './CopyableBlockquote'
import { DirOwnerCtx, useTextBlockDir } from './contexts'
import {
  MD_EM_CLS,
  MD_HEADING_CLS,
  MD_LIST_ITEM_CLS,
  MD_OL_BASE_CLS,
  MD_STRONG_CLS,
  MD_TABLE_CELL_CLS,
  MD_TABLE_HEAD_CELL_CLS,
  MD_TASK_LIST_CLS,
  MD_UL_CLS,
} from './typography'

/**
 * The element overrides that only restyle, and the attribute forwarding they
 * share. Each override rebuilds its element with the renderer's classes and
 * forwards what the sanitizer admitted (`sp` / `spa`); `MD_COMPONENTS` in
 * `MarkdownRenderer.tsx` spreads them beside the overrides that change what an
 * element renders.
 */

/** Forward the `data-sourcepos` attribute from rehypeSourcepos onto the
 *  rendered element. Used in every MD_COMPONENTS override; returns an
 *  empty-valued attribute when sourcePos is disabled (React omits it from
 *  the DOM). */
export const sp = (node?: HastElement) => {
  const v = node?.properties?.['data-sourcepos']
  return { 'data-sourcepos': typeof v === 'string' ? v : undefined }
}

/** `sp` plus every attribute the sanitize schema admits for `tag`.
 *
 *  An MD_COMPONENTS override rebuilds its element to attach a className, and
 *  a rebuild forwards only what it names. Naming just `sp(node)` silently
 *  dropped every attribute `TAG_ATTRS` had already decided was safe: `<ol
 *  start>` renumbered a fence-split step list back to 1, and a raw-HTML table
 *  with `colspan` was admitted by sanitize and then flattened by the override.
 *  Deriving the forward from the same table the sanitizer consults keeps the
 *  two from drifting again — an attribute added there reaches the DOM without
 *  a second edit here.
 *
 *  `className` is excluded because the override owns it. Values are narrowed to
 *  what React will accept as an attribute; `false` is dropped rather than
 *  forwarded, so a boolean attribute is present only when it is actually set.
 *  hast keys stay in their own casing (`colSpan`, not `colspan`) because that
 *  is what React expects — only the allow-list comparison is lowercased. */
export const spa = (tag: string, node?: HastElement): Record<string, string | number | boolean | undefined> => {
  const out: Record<string, string | number | boolean | undefined> = sp(node)
  const allowed = TAG_ATTRS[tag]
  const props = node?.properties
  if (!allowed || !props) return out
  for (const [key, value] of Object.entries(props)) {
    const k = key.toLowerCase()
    if (k === 'classname' || k === 'class' || !allowed.has(k)) continue
    if (typeof value === 'string' || typeof value === 'number' || value === true) out[key] = value
  }
  return out
}

/** `<ol type>` → the CSS `list-style-type` it stands for. Needed because the
 *  attribute is only a presentational hint, which Tailwind's `list-style: none`
 *  preflight overrides; the marker has to be restated as a real declaration. */
const LIST_STYLE_TYPE: Record<string, string> = {
  '1': 'decimal',
  a: 'lower-alpha',
  A: 'upper-alpha',
  i: 'lower-roman',
  I: 'upper-roman',
}

/** The plain text of a React subtree (handles nested elements): heading slugs,
 *  and the visible label of a link. */
export function textOf(node: React.ReactNode): string {
  if (typeof node === 'string') return node
  if (Array.isArray(node)) return node.map(textOf).join('')
  if (isElementWithProps(node)) {
    const props = node.props
    if (typeof props.alt === 'string') return props.alt
    if (props.children != null) return textOf(props.children)
  }
  return ''
}
/** Narrow a ReactNode to a ReactElement whose props may carry `alt`/`children`. */
export function isElementWithProps(
  node: React.ReactNode,
): node is React.ReactElement<{ alt?: string; children?: React.ReactNode }> {
  return typeof node === 'object' && node !== null && 'props' in node
}

/** The heading's id: lowercase; keep letters, numbers and combining marks of
 *  every script (the set GitHub keeps) plus `_`, whitespace and `-`; fold each
 *  whitespace run to one `-`; trim the dashes at either end. `\w` is
 *  ASCII-only in JavaScript (the `u` flag does not widen it), so the class is
 *  spelled with Unicode properties: a heading written in Japanese keeps its
 *  text as its id, and a mixed heading keeps every word instead of collapsing
 *  onto the digits it happens to contain. An ASCII heading yields the same id
 *  either way.
 *
 *  Three marks are dropped first, because they carry no text: the variation
 *  selectors (U+FE0E, U+FE0F) and the keycap enclosure (U+20E3) only turn a
 *  symbol into its emoji form, yet they are combining marks and would survive
 *  the class. `## ⚠️ Risks` keeps the id `risks` instead of gaining an
 *  invisible first character that no `#risks` link can name. */
function slugify(children: React.ReactNode): string | undefined {
  const raw = textOf(children)
    .toLowerCase()
    .replace(/[\uFE0E\uFE0F\u20E3]/g, '')
    .replace(/[^\p{L}\p{N}\p{M}\s_-]/gu, '')
    .replace(/\s+/g, '-')
    .replace(/^-+|-+$/g, '')
  return raw || undefined
}

export const ELEMENT_OVERRIDES = {
  // Headers carry the column's meaning, so never break them mid-label.
  th({ node, children }) { return <DirOwnerCtx.Provider value="item"><th dir="auto" {...spa('th', node)} className={`${MD_TABLE_HEAD_CELL_CLS} whitespace-nowrap`}>{children}</th></DirOwnerCtx.Provider> },
  td({ node, children }) { return <DirOwnerCtx.Provider value="item"><td dir="auto" {...spa('td', node)} className={MD_TABLE_CELL_CLS}>{children}</td></DirOwnerCtx.Provider> },
  blockquote({ node, children }) { return <CopyableBlockquote node={node}>{children}</CopyableBlockquote> },
  hr({ node }) { return <hr {...sp(node)} className="border-border my-4" /> },
  h1({ node, children }) { return <MdHeading level={1} node={node}>{children}</MdHeading> },
  h2({ node, children }) { return <MdHeading level={2} node={node}>{children}</MdHeading> },
  h3({ node, children }) { return <MdHeading level={3} node={node}>{children}</MdHeading> },
  h4({ node, children }) { return <MdHeading level={4} node={node}>{children}</MdHeading> },
  h5({ node, children }) { return <MdHeading level={5} node={node}>{children}</MdHeading> },
  h6({ node, children }) { return <MdHeading level={6} node={node}>{children}</MdHeading> },
  ul({ node, children, className }) { const isTasks = className?.includes('contains-task-list'); return <ul {...sp(node)} className={isTasks ? MD_TASK_LIST_CLS : MD_UL_CLS}>{children}</ul> },
  // `start` must reach the DOM, not be dropped while attaching a className: a
  // fenced block SPLITS the message into independent markdown documents
  // (useBlockAssembler), so the list after a code block is its own <ol> that
  // legitimately begins at 2, 3, … Without `start` every one of those restarts
  // at 1, which is what turned a numbered set of shell steps into four items
  // all labelled "1.". `spa` forwards it — and `type`/`reversed` — from the
  // same table the sanitizer consults.
  ol({ node, children, className }) {
    const isTasks = className?.includes('contains-task-list')
    const type = node?.properties?.type
    // Tailwind's preflight sets `ol { list-style: none }`. That is author CSS,
    // so it beats the presentational hint the `type` attribute carries — simply
    // omitting `list-decimal` for a typed list renders NO marker at all, which
    // is worse than the wrong marker. Map the attribute to an explicit
    // list-style-type instead, inline so it does not depend on Tailwind having
    // scanned an arbitrary-value class. An unrecognized type keeps the decimal
    // default.
    const styleType = typeof type === 'string' ? LIST_STYLE_TYPE[type] : undefined
    const typed = styleType != null && styleType !== 'decimal'
    return (
      <ol
        {...spa('ol', node)}
        style={typed ? { listStyleType: styleType } : undefined}
        className={isTasks ? MD_TASK_LIST_CLS : `${typed ? '' : 'list-decimal '}${MD_OL_BASE_CLS}`}
      >
        {children}
      </ol>
    )
  },
  li({ node, children, className }) { return <MdListItem node={node} task={!!className?.includes('task-list-item')}>{children}</MdListItem> },
  strong({ node, children }) { return <strong {...sp(node)} className={MD_STRONG_CLS}>{children}</strong> },
  em({ node, children }) { return <em {...sp(node)} className={MD_EM_CLS}>{children}</em> },
} as Components

function MdHeading({ level, node, children }: { level: 1 | 2 | 3 | 4 | 5 | 6; node?: HastElement; children?: React.ReactNode }) {
  const { dir, cls } = useTextBlockDir()
  const Tag = `h${level}` as const
  return <Tag {...sp(node)} dir={dir} id={slugify(children)} className={MD_HEADING_CLS[level - 1] + cls}>{children}</Tag>
}

/** A list item picks its own direction, so its marker and indent sit on the
 *  side its text starts from; the one a quote opens with leaves `dir` off (the
 *  quote reads its text) and lays its own lines out with plaintext. */
function MdListItem({ node, task, children }: { node?: HastElement; task: boolean; children?: React.ReactNode }) {
  const opensQuote = useContext(DirOwnerCtx) === node
  const dir = opensQuote ? undefined : 'auto'
  const bidiCls = opensQuote ? ' [unicode-bidi:plaintext]' : ''
  if (!task) return <DirOwnerCtx.Provider value="item"><li dir={dir} {...spa('li', node)} className={MD_LIST_ITEM_CLS + bidiCls}>{children}</li></DirOwnerCtx.Provider>
    // Task items use block flow, NOT flex. The previous `flex items-start` row
    // broke two ways: (1) an item containing a NESTED list (tasks.md shape)
    // laid the child <ul> out BESIDE the text; (2) any item long enough to
    // wrap turned each inline chunk (text node / code chip) into a separate
    // flex item, so text wrapped inside one chunk while siblings floated next
    // to it — and flex min-width:auto blocked wrapping entirely, forcing
    // horizontal scroll. Block flow + hanging indent (pl/-indent pair) keeps
    // the checkbox aligned with the first line and wrapped lines under the
    // text; nested lists reset the indent and drop below.
    //
    // `text-indent` is inherited, so a LOOSE task list (blank line between
    // items) needs care: remark-rehype wraps each item's content in <p> and
    // puts the checkbox inside the FIRST <p>. The first <p> should keep the
    // hanging indent, but every subsequent <p>/block would otherwise inherit
    // the -1.25rem and jut left into the checkbox gutter — hence the
    // `[&>p:not(:first-child)]:indent-0` reset. The checkbox margin/alignment
    // uses a descendant combinator (`[&_input…]`) rather than direct-child so
    // it also lands on the loose-mode checkbox nested inside that first <p>.
    return (
      <DirOwnerCtx.Provider value="item">
      <li
        dir={dir}
        {...spa('li', node)}
        className={`text-sm leading-normal break-words ps-5 -indent-5 [&_input[type=checkbox]]:me-1.5 [&_input[type=checkbox]]:align-middle [&>ul]:indent-0 [&>ol]:indent-0 [&>p:not(:first-child)]:indent-0${bidiCls}`}
      >
        {children}
      </li>
      </DirOwnerCtx.Provider>
    )
}
