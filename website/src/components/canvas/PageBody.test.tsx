import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import PageBody, { pageBlocks } from './PageBody'
import { emptyCanvas, parseCanvas, serializeCanvas, shapeAt, type Shape } from './canvasModel'

describe('a page', () => {
  it('reads headings, lists, to-dos and a table, and drops the table separator', () => {
    const blocks = pageBlocks('## Facts\n- one\n1. first\n2. second\n- [x] done\n\n| A | B |\n|---|---|\n| 1 | 2 |\nplain')
    expect(blocks.map(b => b.type)).toEqual(['h2', 'li', 'li', 'li', 'todo', 'gap', 'table', 'p'])
    expect(blocks[3]).toMatchObject({ ordered: true, index: 2 })
    expect(blocks[6]).toEqual({ type: 'table', rows: [['A', 'B'], ['1', '2']] })
  })

  it('draws links as links that open elsewhere, and never markup of its own', () => {
    render(<PageBody text={'See [IEA](https://www.iea.org) and <b>raw</b>'} ink="#111" />)
    const link = screen.getByRole('link', { name: 'IEA' })
    expect(link.getAttribute('target')).toBe('_blank')
    expect(screen.getByTestId('canvas-page').querySelector('b')).toBeNull()
  })

  it('keeps its format, and a diagram frame its heading, through a save', () => {
    const page: Shape = { id: 'p', kind: 'rect', x: 0, y: 0, w: 432, h: 200, text: '## A', color: 'white', format: 'md' }
    const frame: Shape = { id: 'f', kind: 'section', x: 0, y: 300, w: 400, h: 300, text: 'Fig 1', color: 'white', titleInside: true, subtitle: 'What it shows' }
    const back = parseCanvas(serializeCanvas({ ...emptyCanvas(), shapes: [page, frame] }))
    expect(back.ok && back.canvas.shapes[0].format).toBe('md')
    expect(back.ok && back.canvas.shapes[1]).toMatchObject({ titleInside: true, subtitle: 'What it shows' })
    // A frame titled inside is grabbed by its title band, not above its top edge.
    expect(shapeAt([frame], { x: 100, y: 320 })?.id).toBe('f')
    expect(shapeAt([frame], { x: 100, y: 290 })).toBeNull()
  })
})
