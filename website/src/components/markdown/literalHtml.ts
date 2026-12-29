import type { MdastNode } from './sanitize'

/** Parents whose children are blocks, where the source text needs a paragraph of its own. */
const FLOW_PARENTS = new Set(['root', 'blockquote', 'listItem'])

/** The comments a node opens with. One further in is part of what was typed. */
const LEADING_COMMENTS = /^(?:\s*<!--[\s\S]*?(?:-->|$))+/

/**
 * remark plugin: show raw HTML as the characters that were typed.
 *
 * For a message a person typed (`renderUserContent`): there `<b>name</b>`,
 * `<i>` or `<details>` is text the agent reads as written, so drawing it as
 * markup hides part of what was sent. It stands where
 * `remarkVerbatimUnknownTags` does for other text. A comment stays hidden: the
 * app writes its own markers (`<!-- plan_task_id:... -->`) into message text.
 *
 * An mdast `html` node's `value` is the source substring, and a text node is
 * escaped on render, so no HTML string is built or parsed.
 */
export function remarkLiteralHtml() {
  return (tree: MdastNode) => {
    const walk = (node: MdastNode) => {
      node.children?.forEach((child, i, kids) => {
        if (child.type !== 'html') return walk(child)
        const value = (child.value ?? '').replace(LEADING_COMMENTS, '')
        // Only a comment: left for the sanitizer, which drops it.
        if (!value.trim()) return
        const text: MdastNode = { type: 'text', value, position: child.position }
        kids[i] = FLOW_PARENTS.has(node.type) ? { type: 'paragraph', children: [text], position: child.position } : text
      })
    }
    walk(tree)
  }
}
