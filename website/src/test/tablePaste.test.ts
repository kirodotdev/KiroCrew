import { describe, it, expect } from 'vitest'

import { clipboardTableToMarkdown, tableEdit } from '../utils/tablePaste'

describe('clipboardTableToMarkdown', () => {
  it('turns a spreadsheet HTML table into a GFM table, first row as header, ragged rows padded', () => {
    const html = '<meta charset="utf-8"><style>td{color:red}</style><table><tr><td>Name</td><td align="right">Qty</td><td>Note</td></tr>'
      + '<tr><td>a|b</td><td align="right">2</td></tr></table>'
    expect(clipboardTableToMarkdown(html, 'Name\tQty\tNote\na|b\t2\t')).toBe(
      '| Name | Qty | Note |\n| --- | ---: | --- |\n| a\\|b | 2 |  |',
    )
  })

  it('turns TSV into a table', () => {
    expect(clipboardTableToMarkdown('', 'h1\th2\r\nx\t\r\n')).toBe('| h1 | h2 |\n| --- | --- |\n| x |  |')
  })

  it('leaves text alone that is not a lone table', () => {
    // A web page section: the table plus a paragraph the reader also copied.
    expect(clipboardTableToMarkdown('<p>intro</p><table><tr><td>a</td></tr></table>', 'intro\na')).toBeNull()
    // A code editor puts HTML without a table beside tab-indented text.
    expect(clipboardTableToMarkdown('<div>if x {</div>', 'if x {\n\ty()\n}')).toBeNull()
    // One spreadsheet row, or one column, pastes as the text it is.
    expect(clipboardTableToMarkdown('<table><tr><td>a</td><td>b</td></tr></table>', 'a\tb')).toBeNull()
    expect(clipboardTableToMarkdown('<table><tr><td>a</td></tr><tr><td>b</td></tr></table>', 'a\nb')).toBeNull()
    // Plain text: one line, a line without a tab, uneven columns, every line tab-indented.
    expect(clipboardTableToMarkdown('', 'a\tb')).toBeNull()
    expect(clipboardTableToMarkdown('', 'a\tb\nplain')).toBeNull()
    expect(clipboardTableToMarkdown('', 'a\tb\tc\nd\te')).toBeNull()
    expect(clipboardTableToMarkdown('', '\tfoo()\n\tbar()')).toBeNull()
    // A quoted field may hold a tab; a run of spaces would collapse in the table.
    expect(clipboardTableToMarkdown('', '"North\tEast"\t10\n"South\tWest"\t20')).toBeNull()
    expect(clipboardTableToMarkdown('', 'id\tn\nAB  12\t1')).toBeNull()
    // A narrow no-break space in an amount would become a plain space.
    expect(clipboardTableToMarkdown('', 'id\tn\nx\t1\u202f234')).toBeNull()
    // A field of spaces alone would become an empty cell; an empty field already is one.
    expect(clipboardTableToMarkdown('', 'id\tvalue\nx\t  ')).toBeNull()
    expect(clipboardTableToMarkdown('', 'id\tvalue\nx\t')).not.toBeNull()
    // A code view laid out as a table: its plain text is tab-indented lines.
    expect(clipboardTableToMarkdown('<table><tr><td></td><td>def f():</td></tr><tr><td></td><td>  pass</td></tr></table>', '\tdef f():\n\t  pass')).toBeNull()
    // A caption, hidden text, or two blocks in one cell would be lost or merged.
    const rows = '<tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr>'
    expect(clipboardTableToMarkdown(`<table>${rows}</table>`, 'a\tb\nc\td')).not.toBeNull()
    for (const [extra, text] of [['<caption>Q1</caption>', 'a\tb\nc\td'], ['<tr><td><p>10 Main St</p><p>Boston</p></td><td>e</td></tr>', 'x\te\na\tb\nc\td'],
      ['<tr><td>f<span style="Visibility: hidden">x</span></td><td>g</td></tr>', 'f\tg\na\tb\nc\td']]) {
      expect(clipboardTableToMarkdown(`<table>${extra}${rows}</table>`, text)).toBeNull()
    }
    // Text hidden by a class is not in the plain text; a run of spaces is refused on both paths.
    expect(clipboardTableToMarkdown(`<style>.h{display:none}</style><table><tr><td>a</td><td>b<span class="h">S</span></td></tr>${rows}</table>`, 'a\tb\na\tb\nc\td')).toBeNull()
    expect(clipboardTableToMarkdown('<table><tr><td>id</td><td>n</td></tr><tr><td>AB  12</td><td>1</td></tr></table>', 'id\tn\nAB  12\t1')).toBeNull()
  })
})

describe('tableEdit', () => {
  const T = '| a |\n| --- |'
  const at = (line: number, character: number) => ({ line, character })

  it('separates the table from text around it with blank lines and puts the caret after it', () => {
    expect(tableEdit('Intro text\r\nnext', { start: at(0, 6), end: at(0, 5) }, T, '\r\n')).toEqual({
      edit: { range: { start: at(0, 5), end: at(0, 6) }, newText: '\r\n\r\n| a |\r\n| --- |\r\n\r\n' },
      caret: at(3, 7),
    })
    // At an indented empty line under a paragraph: the indent is replaced.
    expect(tableEdit('para\n  \nnext', { start: at(1, 2), end: at(1, 2) }, T, '\n')).toEqual({
      edit: { range: { start: at(1, 0), end: at(1, 2) }, newText: '\n| a |\n| --- |\n' },
      caret: at(3, 7),
    })
  })

  it('does not convert inside a fenced code block', () => {
    expect(tableEdit('```text\n\n```', { start: at(1, 0), end: at(1, 0) }, T, '\n')).toBeNull()
    // A fence line with an info string opens a block; it never closes one.
    expect(tableEdit('```\n```ts\n\n```', { start: at(2, 0), end: at(2, 0) }, T, '\n')).toBeNull()
    // A selection that ends inside a fence.
    expect(tableEdit('x\n```\ny', { start: at(0, 0), end: at(2, 1) }, T, '\n')).toBeNull()
    // On the opening fence line itself, and in a fence inside a list item or a quote.
    expect(tableEdit('```text\ndata\n```', { start: at(0, 7), end: at(0, 7) }, T, '\n')).toBeNull()
    expect(tableEdit('1. Step\n\n    ```sh\n    \n    ```', { start: at(3, 4), end: at(3, 4) }, T, '\n')).toBeNull()
    expect(tableEdit('> ```\n> \n> ```', { start: at(1, 2), end: at(1, 2) }, T, '\n')).toBeNull()
    expect(tableEdit('- ```sh\n  \n  ```', { start: at(1, 2), end: at(1, 2) }, T, '\n')).toBeNull()
    // A line that starts with an inline span opens no fence.
    expect(tableEdit('```x``` is inline\n\n', { start: at(1, 0), end: at(1, 0) }, T, '\n')).not.toBeNull()
    expect(tableEdit('```text\n```\n', { start: at(2, 0), end: at(2, 0) }, T, '\n')).not.toBeNull()
  })
})
