import { render } from '@testing-library/react'
import chatTypes from '../../types/index.chat.ts?raw'
import type { BlockType } from '../../types'
import { parseBlocks } from '../../hooks/useBlockAssembler'
import MarkdownRenderer from '../MarkdownRenderer'
import { PeerContentCtx } from './contexts'
import { ALLOWED_TAGS } from './sanitize'

/**
 * A crew room message (`PeerContentCtx`) draws only PeerMarkdown's allowed list.
 * These walk every block type the block assembler makes and every tag the
 * sanitizer admits, so a block type added later fails here until someone
 * decides how another machine's text draws it.
 */

/** The elements the message itself may draw; a code block's, table's or quote's own controls are left out (`drawnTags`). */
const DRAWN = new Set(['div', 'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em', 'del', 'code', 'blockquote', 'ul', 'ol', 'li', 'input', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'a'])
/** Elements that load an address or act on one; none may come from a crew message. */
const LOADS = 'img, picture, source, video, audio, iframe, object, embed, image, use, link, script'

/** One message per block type, each with text that must show as written. */
const BLOCK_SAMPLES: Record<BlockType, { content: string; shows: string }> = {
  // A diagram fence inside a quote stays in the markdown block.
  markdown: { content: '> quoted\n>\n> ```mermaid\n> flowchart LR\n>   Q@{ img: "/api/file-raw?path=%2Fq.png" }\n> ```', shows: 'Q@{ img: "/api/file-raw?path=%2Fq.png" }' },
  code: { content: '```plantuml\n@startuml\nA -> B\n@enduml\n```', shows: 'A -> B' },
  diff: { content: '```diff\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n```', shows: '+new' },
  mermaid: { content: '```mermaid\nflowchart LR\n  A@{ img: "/api/file-raw?path=%2Fx.png", label: "a" }\n  click A "/sessions"\n```', shows: 'click A "/sessions"' },
  excalidraw: { content: '```excalidraw\n{"type":"excalidraw","elements":[]}\n```', shows: '"elements":[]' },
  widget: { content: '<mcwidget title="Status widget">\n<div>live widget body</div>\n</mcwidget>', shows: '<mcwidget title="Status widget">' },
}

function renderPeer(content: string) {
  return render(<PeerContentCtx.Provider value={true}><MarkdownRenderer content={content} softBreaks /></PeerContentCtx.Provider>).container
}

/** Every element the message drew, leaving out a code block's and any button's own markup. */
function drawnTags(root: HTMLElement): string[] {
  return [...root.querySelectorAll('*')].filter(el => !el.closest('.code-block, button')).map(el => el.tagName.toLowerCase())
}

describe('PeerMarkdown', () => {
  it('has a sample for every block type', () => {
    const declared = /export type BlockType = ([^\n]+)/.exec(chatTypes)?.[1] ?? ''
    expect(Object.keys(BLOCK_SAMPLES).sort()).toEqual([...declared.matchAll(/'(\w+)'/g)].map(m => m[1]).sort())
  })

  it.each(Object.entries(BLOCK_SAMPLES))('draws a %s block as the text it was written as', (type, { content, shows }) => {
    // The sample really is that block type outside a crew room.
    expect(parseBlocks(content, false).map(b => b.type)).toContain(type)
    const root = renderPeer(content)
    expect(root).toHaveTextContent(shows, { normalizeWhitespace: false })
    expect(root.querySelector(LOADS)).toBeNull()
    expect(drawnTags(root).filter(tag => !DRAWN.has(tag))).toEqual([])
  })

  it('shows raw HTML inside a quote as written, without the quote\'s markers', () => {
    const root = renderPeer('> <div>\n> quoted body\n> </div>')
    // Each line ends in a <br> and a line break; the quote's own `> ` markers are not part of the text.
    expect(root.querySelector('blockquote')).toHaveTextContent('<div>\nquoted body\n</div>', { normalizeWhitespace: false })
    expect(root.querySelector(LOADS)).toBeNull()
  })

  it.each([...ALLOWED_TAGS])('shows a raw <%s> as its text', tag => {
    const written = `<${tag} src="/api/file-raw?path=%2Fx.png" srcset="/x.png 1x">`
    const root = renderPeer(`before ${written}inner</${tag}> after`)
    expect(root).toHaveTextContent(written, { normalizeWhitespace: false })
    expect(root.querySelector(LOADS)).toBeNull()
    expect(drawnTags(root).filter(t => !DRAWN.has(t))).toEqual([])
  })

  it('keeps a GFM alert quote a quote with its marker line, since it has no callout title or icon', () => {
    const root = renderPeer('> [!WARNING]\n> Body')
    expect(root.querySelector('.mc-callout, .mc-callout-title, .mc-callout-icon')).toBeNull()
    expect(root.querySelector('blockquote')).toHaveTextContent('[!WARNING]')
  })
})
